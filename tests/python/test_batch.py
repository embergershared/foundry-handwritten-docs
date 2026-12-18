"""Reading a long document page by page, with fake clients: nothing is sent or billed."""

import asyncio
import copy
import logging
import signal
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError
from openai import APIConnectionError, AsyncOpenAI, BadRequestError
from pypdf import PdfReader, PdfWriter
from test_recognize import (
    DI_ENDPOINT,
    OPENAI_ENDPOINT,
    READINGS,
    SERVICE,
    UNITS,
    Fakes,
    completion,
    grants,
    no_sleep,
    set_targets,
    unit_of,
)

from handwritten_docs import batch
from handwritten_docs.batch import (
    BatchError,
    Report,
    StopFlag,
    Usage,
    duration,
    expected,
    finished,
    list_price,
    make_plan,
    page_ranges,
    read_pages,
    run_folder,
)
from handwritten_docs.config import (
    BatchSettings,
    DocumentSettings,
    ServiceSettings,
    Settings,
    load_service_settings,
)
from handwritten_docs.demo import generate
from handwritten_docs.document import build_document, document_repeats
from handwritten_docs.pages import (
    Document,
    DocumentError,
    PageText,
    load_document,
    load_repeats,
    page_file,
)
from handwritten_docs.saves import load_page
from handwritten_docs.storage import digest, file_hash, read_json, write_json

SETTINGS = Settings()
OPTIONS = BatchSettings()
DOCUMENT = DocumentSettings(default_image_dpi=72)
LIMIT = SETTINGS.max_json_bytes
PAGES = 25  # more than one analysis may hold (max_pages, 20)


@pytest.fixture
def case(tmp_path: Path) -> tuple[Path, Fakes, Path]:
    """A 25-page PDF, every page the synthetic one, so one fake answer fits them all."""
    single, evidence = generate(tmp_path / "input")
    writer = PdfWriter()
    for _ in range(PAGES):
        writer.add_page(PdfReader(single).pages[0])
    source = tmp_path / "input" / "long.pdf"
    with source.open("wb") as target:
        writer.write(target)
    return source, Fakes(evidence), tmp_path / "read"


def approval(source: Path, last: int = PAGES, **changes: Any) -> Any:
    return grants(source, approved_pages=list(range(1, last + 1)), **changes)


def read(
    source: Path,
    fakes: Fakes,
    output: Path,
    pages: str,
    service: ServiceSettings = SERVICE,
    **options: Any,
) -> Report:
    allowed = approval(source)
    plan = make_plan(source, pages, output, SETTINGS, service, allowed)
    return asyncio.run(
        read_pages(
            source,
            plan,
            output,
            SETTINGS,
            service,
            options.pop("options", OPTIONS),
            allowed,
            fakes.factory,
            no_sleep,
            **options,
        )
    )


def failing_di(fakes: Fakes, errors: dict[int, Exception]) -> None:
    """Document Intelligence fails on the given calls, counted from 1."""
    poller = fakes.di.begin_analyze_document.return_value
    calls = iter(range(1, 1000))

    async def submit(*args: Any, **kwargs: Any) -> Any:
        error = errors.get(next(calls))
        if error:
            raise error
        return poller

    fakes.di.begin_analyze_document.side_effect = submit


def http_error(status: int) -> HttpResponseError:
    error = HttpResponseError("synthetic secret message")
    error.status_code = status
    return error


def statuses(report: Report) -> dict[int, str]:
    return {outcome.page: outcome.status for outcome in report.pages}


# Reading and resuming


def test_a_range_over_the_analysis_limit_is_read_one_run_per_page(case: tuple) -> None:
    source, fakes, output = case
    report = read(source, fakes, output, f"1-{PAGES}")
    assert (report.requested, report.read, report.failed, report.not_reached) == (25, 25, 0, 0)
    assert report.stopped == ""
    assert fakes.di.begin_analyze_document.call_count == PAGES
    assert fakes.parse.call_count == PAGES * len(UNITS)
    assert all(finished(output, number, LIMIT) for number in range(1, PAGES + 1))
    evidence = read_json(run_folder(output, 25) / "evidence.json", LIMIT)
    assert [page["source_page"] for page in evidence["pages"]] == [25]
    assert evidence["pages"][0]["local_review"]["reviewer"] == ""
    assert report.usage == Usage(
        layout_pages=25,
        units=25 * len(UNITS),
        prompt_tokens=25 * len(UNITS) * 10,
        completion_tokens=25 * len(UNITS) * 5,
    )
    assert Report.model_validate(read_json(output / "report.json", LIMIT)) == report


def test_a_rerun_sends_only_the_missing_pages_and_changes_no_run(case: tuple) -> None:
    source, fakes, output = case
    read(source, fakes, output, "2-3")
    before = {p: file_hash(p) for p in (output / "runs").rglob("*") if p.is_file()}
    report = read(source, fakes, output, "1-4")
    assert statuses(report) == {1: "read", 2: "read before", 3: "read before", 4: "read"}
    assert fakes.di.begin_analyze_document.call_count == 4
    assert all(file_hash(path) == known for path, known in before.items())
    opened = fakes.opened
    assert read(source, fakes, output, "1-4").read == 4
    assert fakes.opened == opened  # nothing left to read: no client at all


def test_a_library_upgrade_does_not_make_a_page_another_run(
    case: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, fakes, output = case
    read(source, fakes, output, "1")
    before = file_hash(run_folder(output, 1) / "analysis.json")
    monkeypatch.setattr("handwritten_docs.pipeline.version", lambda name: "999.0")
    read(source, fakes, output, "1-2")
    assert file_hash(run_folder(output, 1) / "analysis.json") == before


def test_a_page_stopped_after_its_evidence_is_finished_without_a_request(
    case: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, fakes, output = case

    def no_space(*args: Any) -> None:
        raise OSError("synthetic disk error")

    monkeypatch.setattr(batch, "analyze", no_space)
    report = read(source, fakes, output, "1-2")
    assert "local file" in report.stopped and report.not_reached == 2
    evidence = file_hash(run_folder(output, 1) / "evidence.json")
    sent = fakes.parse.call_count
    monkeypatch.undo()
    assert read(source, fakes, output, "1").read == 1
    assert fakes.parse.call_count == sent
    assert file_hash(run_folder(output, 1) / "evidence.json") == evidence


def test_the_operator_stops_between_two_requests_and_nothing_is_held(case: tuple) -> None:
    source, fakes, output = case
    stop = StopFlag()

    async def answer_then_stop(**kwargs: Any) -> SimpleNamespace:
        stop.requested = fakes.parse.call_count == len(UNITS) + 2  # in the middle of page 2
        return await fakes.answer(**kwargs)

    fakes.parse.side_effect = answer_then_stop
    report = read(source, fakes, output, "1-3", stop=stop)
    assert report.stopped == "stopped by the operator"
    assert (report.read, report.failed, report.not_reached) == (1, 0, 2)
    assert not list(output.rglob("*-submission.json"))
    fakes.parse.side_effect = fakes.answer
    assert read(source, fakes, output, "1-3").read == 3
    assert fakes.parse.call_count == 3 * len(UNITS)  # no unit was sent twice
    assert fakes.di.begin_analyze_document.call_count == 3


# Failures


def test_a_failed_page_is_reported_and_the_others_are_read(case: tuple) -> None:
    source, fakes, output = case
    failing_di(fakes, {2: http_error(400)})
    report = read(source, fakes, output, "1-3")
    assert statuses(report) == {1: "read", 2: "failed", 3: "read"}
    assert report.pages[1].reason == "HttpResponseError, HTTP 400"
    # The page was refused, not left unknown: a later run may send it.
    assert statuses(read(source, fakes, output, "1-3")) == {
        1: "read before",
        2: "read",
        3: "read before",
    }


def test_a_page_with_too_many_lines_is_skipped_before_any_vision_request(case: tuple) -> None:
    source, fakes, output = case
    service = SERVICE.model_copy(update={"max_units_per_page": 3})
    report = read(source, fakes, output, "1-2", service)
    assert [outcome.reason for outcome in report.pages] == [
        "more than 3 lines and marks on the page"
    ] * 2
    assert fakes.parse.call_count == 0
    assert (report.usage.layout_pages, report.stopped) == (2, "")


def test_a_lost_answer_holds_its_page_only_and_is_never_sent_again(case: tuple) -> None:
    source, fakes, output = case
    lost = APIConnectionError(request=httpx.Request("POST", OPENAI_ENDPOINT))

    async def lose_one(**kwargs: Any) -> SimpleNamespace:
        if fakes.parse.call_count == 2:
            raise lost
        return await fakes.answer(**kwargs)

    fakes.parse.side_effect = lose_one
    assert statuses(read(source, fakes, output, "1-2")) == {1: "failed", 2: "read"}
    sent = fakes.parse.call_count
    report = read(source, fakes, output, "1-2")
    assert statuses(report) == {1: "failed", 2: "read before"}
    assert "never came" in report.pages[0].reason
    assert fakes.parse.call_count == sent
    # After checking the usage, the owner deletes the marker: only the missing units are sent.
    next(output.rglob("*-submission.json")).unlink()
    assert read(source, fakes, output, "1-2").read == 2
    assert fakes.parse.call_count == sent + len(UNITS) - 1


@pytest.mark.parametrize(
    "error", [http_error(403), ClientAuthenticationError("synthetic: no token")]
)
def test_refused_access_stops_the_run_and_holds_no_page(case: tuple, error: Exception) -> None:
    source, fakes, output = case
    failing_di(fakes, {2: error})
    report = read(source, fakes, output, "1-5")
    assert "refused access" in report.stopped
    assert (report.read, report.failed, report.not_reached) == (1, 1, 3)
    assert fakes.di.begin_analyze_document.call_count == 2
    assert read(source, fakes, output, "1-5").read == 5


def test_a_sign_in_lost_during_the_vision_pass_holds_no_unit(case: tuple) -> None:
    source, fakes, output = case

    async def signed_out(**kwargs: Any) -> SimpleNamespace:
        raise ClientAuthenticationError("synthetic: no token")

    fakes.parse.side_effect = signed_out
    assert "refused access" in read(source, fakes, output, "1-2").stopped
    assert not list(output.rglob("*-submission.json"))


def test_service_failures_page_after_page_stop_the_run(case: tuple) -> None:
    source, fakes, output = case
    # Pages 1 and 2 fail, page 3 is read, then 4, 5 and 6 fail: three in a row.
    failing_di(fakes, {n: http_error(503) for n in (1, 2, 4, 5, 6)})
    report = read(source, fakes, output, "1-9")
    assert report.stopped == "the service failed on 3 pages in a row"
    assert (report.read, report.failed, report.not_reached) == (1, 5, 3)
    # A 503 may have been accepted: those pages wait for a person, and only those.
    again = read(source, fakes, output, "1-9")
    held = [outcome.page for outcome in again.pages if "never came" in outcome.reason]
    assert (held, again.read, again.stopped) == ([1, 2, 4, 5, 6], 4, "")


def test_requests_the_service_never_accepts_stop_the_run(case: tuple) -> None:
    source, fakes, output = case
    response = httpx.Response(400, request=httpx.Request("POST", OPENAI_ENDPOINT))
    fakes.parse.side_effect = BadRequestError(
        "synthetic", response=response, body={"code": "unsupported_parameter"}
    )
    report = read(source, fakes, output, "1-9")
    assert report.stopped == "the service failed on 3 pages in a row"
    assert (report.failed, report.not_reached, report.usage.layout_pages) == (3, 6, 3)
    assert not list(output.rglob("*-submission.json"))


def test_a_lost_sign_in_reaches_the_stage_as_such() -> None:
    """The real client hands a failing token provider's error through, with nothing sent."""

    async def no_token() -> str:
        raise ClientAuthenticationError("synthetic: no token")

    async def call() -> None:
        async with AsyncOpenAI(
            base_url=OPENAI_ENDPOINT, api_key=no_token, max_retries=0
        ) as client:
            await client.beta.chat.completions.parse(model="m", messages=[])

    with pytest.raises(ClientAuthenticationError):
        asyncio.run(call())


def test_the_line_limit_is_a_setting(command: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HANDWRITTEN_DOCS_MAX_UNITS_PER_PAGE", "200")
    assert load_service_settings().max_units_per_page == 200


def test_a_folder_takes_one_pdf_read_one_way(case: tuple) -> None:
    source, fakes, output = case
    read(source, fakes, output, "1")
    other = SERVICE.model_copy(update={"vision_model": "gpt-4.1"})
    with pytest.raises(BatchError, match="use a new folder"):
        read(source, fakes, output, "2", other)
    assert fakes.di.begin_analyze_document.call_count == 1


# The plan and the command


def test_the_estimate_follows_the_measured_pages() -> None:
    service = ServiceSettings(
        tenant_id="t",
        di_endpoint=DI_ENDPOINT,
        openai_endpoint=OPENAI_ENDPOINT,
        vision_deployment="d",
    )
    seconds, usage = expected(30, OPTIONS.units_per_page, OPTIONS)
    assert duration(seconds) == "1 h 30 min"
    # 30 pages at 1.6 cents, 1,845,000 tokens in and 135,300 out.
    assert list_price(usage, service) == pytest.approx(0.48 + 4.059 + 1.4883)
    other = service.model_copy(update={"vision_model": "gpt-4.1"})
    assert list_price(usage, other) is None
    assert (duration(20), duration(300)) == ("under a minute", "5 min")
    assert page_ranges([1, 2, 3, 7, 9, 10]) == "1-3, 7, 9-10"


@pytest.fixture
def command(case: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    source, fakes, output = case
    set_targets(monkeypatch, SERVICE.vision_deployment)
    monkeypatch.setenv("HANDWRITTEN_DOCS_RECOGNITION_PROFILE", "144dpi")

    def call(*args: str, last: int = PAGES, approve: bool = True) -> int:
        line = [str(source), "--output", str(output), *args]
        if approve:
            write_json(tmp_path / "approval.json", approval(source, last))
            line += ["--authorization", str(tmp_path / "approval.json")]
        return batch.main(line, fakes.factory, no_sleep)

    return call


def test_without_start_the_command_shows_the_plan_and_sends_nothing(
    case: tuple, command: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    source, fakes, output = case
    with caplog.at_level(logging.INFO):
        assert command("--pages", "1-25") == 0
        assert command("--pages", "1-25", approve=False) == 0
    assert "Plan: 25 pages (1-25), 0 already read, 25 to read" in caplog.text
    assert "at list prices" in caplog.text
    assert "covers every page" in caplog.text and "not checked" in caplog.text
    assert fakes.opened == 0 and not output.exists()


def test_start_needs_an_approval_for_every_page(
    case: tuple, command: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    _, fakes, output = case
    with caplog.at_level(logging.INFO):
        assert command("--pages", "19-25", "--start", last=20) == 1
    assert "does not cover pages 21-25" in caplog.text
    with pytest.raises(SystemExit):
        command("--pages", "1", "--start", approve=False)
    assert command("--pages", "20-40", "--start") == 1
    assert fakes.opened == 0 and not output.exists()


def test_the_command_reads_and_logs_no_private_detail(
    case: tuple, command: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    source, fakes, output = case
    failing_di(fakes, {2: http_error(400)})
    handler = signal.getsignal(signal.SIGINT)
    with caplog.at_level(logging.INFO):
        assert command("--pages", "1-2", "--start") == 1
        assert command("--pages", "1-2", "--start") == 0
    assert signal.getsignal(signal.SIGINT) is handler
    assert "Page 2 is not read: HttpResponseError, HTTP 400" in caplog.text
    report = (output / "report.json").read_text(encoding="utf-8")
    private = [text for text in READINGS.values() if text]
    private += ["example.invalid", "secret", source.name, str(output), SERVICE.vision_deployment]
    for text in private:
        assert text not in caplog.text and text not in report


def test_ctrl_c_ends_the_command_cleanly(
    case: tuple, command: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    _, fakes, output = case

    async def interrupted(**kwargs: Any) -> SimpleNamespace:
        if fakes.parse.call_count == 2:
            signal.raise_signal(signal.SIGINT)
        unit = unit_of(SimpleNamespace(kwargs=kwargs))
        return completion(unit, READINGS[unit])

    fakes.parse.side_effect = interrupted
    with caplog.at_level(logging.INFO):
        assert command("--pages", "1-2", "--start") == 1
    assert "stopped by the operator" in caplog.text
    assert fakes.parse.call_count == 2
    assert not list(output.rglob("*-submission.json"))


# The reader's document from a batch folder


def test_the_document_takes_the_batch_folder_and_grows_with_it(
    case: tuple, tmp_path: Path
) -> None:
    source, fakes, output = case
    with pytest.raises(DocumentError, match="no finished page"):
        (output / "runs").mkdir(parents=True)
        build_document(source, [output], tmp_path / "document", SETTINGS, DOCUMENT, "Synthetic")
    failing_di(fakes, {2: http_error(400)})
    read(source, fakes, output, "1-3")
    folder = tmp_path / "document"
    first = build_document(source, [output], folder, SETTINGS, DOCUMENT, "Synthetic")
    assert [entry.page for entry in first.pages if entry.read] == [1, 3]
    before = file_hash(page_file(folder, 1))
    read(source, fakes, output, "1-3")
    second = build_document(source, [output], folder, SETTINGS, DOCUMENT)
    assert [entry.page for entry in second.pages if entry.read] == [1, 2, 3]
    assert file_hash(page_file(folder, 1)) == before


def two_spellings(source: Path, fakes: Fakes, output: Path, folder: Path) -> Document:
    """Page 1 reads a word as both services do; page 2's vision reading is one letter off."""

    async def answer(**kwargs: Any) -> SimpleNamespace:
        unit = unit_of(SimpleNamespace(kwargs=kwargs))
        second_page = fakes.parse.call_count > len(UNITS)
        text = "Check clearanse" if second_page and unit == "L002" else READINGS[unit]
        return completion(unit, text)

    # Document Intelligence misreads the same word on page 2, so that page alone confirms nothing.
    raw = asyncio.run(fakes.di.begin_analyze_document()).result.return_value.as_dict()
    wrong = copy.deepcopy(raw)
    wrong["content"] = raw["content"].replace("clearance", "clearanxe")
    for entry in (*wrong["pages"][0]["words"], *wrong["pages"][0]["lines"]):
        entry["content"] = entry["content"].replace("clearance", "clearanxe")
    results = iter([raw, wrong])
    poller = fakes.di.begin_analyze_document.return_value
    poller.result.side_effect = lambda: _result(next(results))
    fakes.parse.side_effect = answer
    read(source, fakes, output, "1-2")
    return build_document(source, [output], folder, SETTINGS, DOCUMENT, "Synthetic")


def _result(raw: dict[str, Any]) -> Any:
    return SimpleNamespace(as_dict=lambda: raw)


def test_the_repeated_word_check_covers_every_page_and_changes_none(
    case: tuple, tmp_path: Path
) -> None:
    source, fakes, output = case
    folder = tmp_path / "document"
    document = two_spellings(source, fakes, output, folder)
    page = load_page(folder, document, 2, LIMIT)
    assert page is not None
    line = next(line for line in page.lines if line.text == "Check clearanse")
    # Alone, the page offers nothing: the other spelling is only on page 1.
    assert "clearance" not in line.alternatives
    flags = load_repeats(folder, load_document(folder, LIMIT), LIMIT)
    assert flags == {line.id: ["clearance"]}
    assert page.version == 1
    # A line a person reviewed is not flagged again.
    reviewed = page.model_dump()
    for entry in reviewed["lines"]:
        if entry["id"] == line.id:
            entry |= {"status": "reviewed", "reviewer": "A", "reviewed_at": "2026-12-17T00:00:00Z"}
    first = load_page(folder, document, 1, LIMIT)
    assert first is not None
    assert document_repeats([first, PageText.model_validate(reviewed)], SETTINGS) == {}


def test_a_document_without_the_repeat_file_still_opens(case: tuple, tmp_path: Path) -> None:
    source, fakes, output = case
    folder = tmp_path / "document"
    read(source, fakes, output, "1")
    document = build_document(source, [output], folder, SETTINGS, DOCUMENT, "Synthetic")
    (folder / "repeats.json").unlink()
    assert load_repeats(folder, document, LIMIT) == {}
    write_json(folder / "repeats.json", {"source_sha256": digest("other"), "lines": {}})
    with pytest.raises(DocumentError, match="another PDF"):
        load_repeats(folder, document, LIMIT)
