"""Reads a long document page by page: opt-in, live, and resumable after a stop.

Without `--start` it only shows the plan: pages, time, list-price cost and whether the approval
covers every page. No client is opened and nothing is sent.

Each page becomes a finished run of its own (`runs/0041/` with its evidence and analysis), not a
part of a group: a page that fails and is read later never changes the pages around it, whose run
IDs the reader's document relies on (document.py). A rerun sends only what is missing.
"""

import argparse
import asyncio
import json
import logging
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from azure.core.exceptions import AzureError, ClientAuthenticationError
from openai import OpenAIError
from pydantic import ValidationError
from pypdf.errors import PdfReadError
from pypdfium2 import PdfiumError

from .config import (
    ADD_ON_PAGE_PRICE,
    LAYOUT_PAGE_PRICE,
    VISION_TOKEN_PRICES,
    BatchSettings,
    ServiceSettings,
    Settings,
    load_service_settings,
    load_settings,
)
from .document import RUNS_FOLDER
from .models import Record
from .pdf import open_pdf
from .pipeline import analyze, protect_output
from .recognize import (
    SDK_LOGGERS,
    ClientFactory,
    OtherRequestError,
    Pacer,
    TooManyUnitsError,
    authorize,
    build_evidence,
    open_clients,
    recognize_page,
    request_inputs,
)
from .services import PROMPT_VERSION, OutcomeUnknownError, RecognitionAuthorization
from .storage import digest, file_hash, read_json, select_pages, write_json

LOGGER = logging.getLogger(__name__)
INPUTS_FILE = "inputs.json"
REPORT_FILE = "report.json"

# The service refuses this caller or target: every other page would be refused too.
STOPPING_STATUS = frozenset({401, 403, 404})
UNKNOWN_OUTCOME = (
    "a request was sent and its answer never came; check the service usage, then delete its "
    "marker in the recognition folder"
)


class StopRequestedError(Exception):
    """The operator asked to stop; raised between two requests, so none is left unanswered."""


class BatchError(ValueError):
    """Safe to show and log: page numbers and fixed wording only."""


class PageOutcome(Record):
    page: int
    status: Literal["read", "read before", "failed"]
    reason: str = ""


class Usage(Record):
    """What pages used, from the answers saved: a failed page counts for the part it used."""

    layout_pages: int = 0
    units: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def plus(self, other: "Usage") -> "Usage":
        return Usage(**{k: v + getattr(other, k) for k, v in self.model_dump().items()})


class Report(Record):
    """`report.json`: counts only, never document text, names, endpoints or identifiers."""

    schema_version: Literal["1"] = "1"
    vision_model: str
    recognition_profile: str
    requested: int
    read: int
    failed: int
    not_reached: int
    # Why the run ended before the last page; empty when it did not.
    stopped: str
    # This run only; `usage` and the price cover the pages since their first request.
    seconds: float
    usage: Usage
    list_price_usd: float | None
    pages: list[PageOutcome]


@dataclass
class StopFlag:
    """Set by Ctrl+C; checked before each request and each page."""

    requested: bool = False

    def check(self) -> None:
        if self.requested:
            raise StopRequestedError


@dataclass(frozen=True)
class Plan:
    pages: list[int]
    done: list[int]
    not_approved: list[int] = field(default_factory=list)

    @property
    def missing(self) -> list[int]:
        done = set(self.done)
        return [number for number in self.pages if number not in done]


def page_ranges(pages: list[int]) -> str:
    """`41-44, 46` for a sorted page list."""
    parts: list[list[int]] = []
    for number in pages:
        if parts and number == parts[-1][1] + 1:
            parts[-1][1] = number
        else:
            parts.append([number, number])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in parts) or "none"


def list_price(usage: Usage, service: ServiceSettings) -> float | None:
    prices = VISION_TOKEN_PRICES.get(service.vision_model)
    if prices is None:
        return None
    page = LAYOUT_PAGE_PRICE + ADD_ON_PAGE_PRICE * len(service.di_features)
    return (
        usage.layout_pages * page
        + usage.prompt_tokens * prices[0]
        + usage.completion_tokens * prices[1]
    )


def expected(pages: int, units_per_page: int, options: BatchSettings) -> tuple[float, Usage]:
    """Seconds and usage of a number of pages, from the measured averages."""
    units = pages * units_per_page
    return units * options.seconds_per_unit, Usage(
        layout_pages=pages,
        units=units,
        prompt_tokens=units * options.prompt_tokens_per_unit,
        completion_tokens=units * options.completion_tokens_per_unit,
    )


def duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if not minutes:
        return "under a minute"
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def money(amount: float | None) -> str:
    return "a cost not known for this model" if amount is None else f"USD {amount:.2f}"


def run_folder(output: Path, page: int) -> Path:
    return output / RUNS_FOLDER / f"{page:04d}"


def finished(output: Path, page: int, limit: int) -> bool:
    """The page has its evidence and an analysis made from it, whatever library made that."""
    folder = run_folder(output, page)
    if not (folder / "analysis.json").exists() or not (folder / "evidence.json").exists():
        return False
    analysis = read_json(folder / "analysis.json", limit)
    return analysis["evidence_sha256"] == digest(read_json(folder / "evidence.json", limit))


def check_inputs(
    output: Path, source_sha256: str, service: ServiceSettings, settings: Settings
) -> dict[str, str]:
    """One folder holds one PDF read one way; returns what identifies both."""
    inputs = {
        "source_sha256": source_sha256,
        "recognition_sha256": digest(request_inputs(service, settings)),
    }
    path = output / INPUTS_FILE
    if path.exists() and read_json(path, settings.max_json_bytes) != inputs:
        raise BatchError(
            "the output folder holds another PDF, or pages read with another model, profile or "
            "setting; use a new folder"
        )
    return inputs


def make_plan(
    source: Path,
    pages: str,
    output: Path,
    settings: Settings,
    service: ServiceSettings,
    grants: RecognitionAuthorization | None,
) -> Plan:
    """The pages of a range, those already read, and those the approval leaves out. Offline."""
    protect_output(source, output)
    count = len(open_pdf(source, settings).pages)
    try:
        selected = select_pages(pages, count, count)
    except ValueError:
        raise BatchError(f"the page range is not valid; the PDF has {count} pages") from None
    source_sha256 = file_hash(source)
    check_inputs(output, source_sha256, service, settings)
    not_approved = []
    for number in selected if grants else []:
        try:
            authorize(grants, service, source_sha256, [number])
        except PermissionError:
            not_approved.append(number)
    done = [n for n in selected if finished(output, n, settings.max_json_bytes)]
    return Plan(pages=selected, done=done, not_approved=not_approved)


def log_plan(plan: Plan, service: ServiceSettings, options: BatchSettings, approval: bool) -> None:
    LOGGER.info(
        "Plan: %d pages (%s), %d already read, %d to read, with %s and %s",
        len(plan.pages),
        page_ranges(plan.pages),
        len(plan.done),
        len(plan.missing),
        service.vision_model,
        service.recognition_profile,
    )
    if plan.missing:
        seconds, usage = expected(len(plan.missing), options.units_per_page, options)
        most_seconds, most = expected(len(plan.missing), options.dense_units_per_page, options)
        LOGGER.info(
            "Expected: about %s and %s at list prices; %s and %s if every page were as dense as "
            "the densest one measured",
            duration(seconds),
            money(list_price(usage, service)),
            duration(most_seconds),
            money(list_price(most, service)),
        )
    if not approval:
        LOGGER.info("Approval: not checked, no approval file was given")
    elif plan.not_approved:
        LOGGER.warning(
            "Approval: does not cover pages %s, or names another PDF or endpoint",
            page_ranges(plan.not_approved),
        )
    else:
        LOGGER.info("Approval: covers every page, for this PDF and both endpoints")


def spent(work: Path, page: int, limit: int) -> Usage:
    """What a page used, from each answer saved, whether the page is complete or not."""
    usages = [
        read_json(path, limit)["reading"]["usage"]
        for path in sorted((work / f"page-{page}-units").glob("*.json"))
        if not path.name.endswith("-submission.json")
    ]
    return Usage(
        layout_pages=int((work / f"page-{page}-di.json").exists()),
        units=len(usages),
        prompt_tokens=sum(u.get("prompt_tokens", 0) for u in usages),
        completion_tokens=sum(u.get("completion_tokens", 0) for u in usages),
    )


def page_reason(error: Exception, service: ServiceSettings) -> str:
    """Why a page failed, in fixed words: an error's own message can hold document text."""
    if isinstance(error, TooManyUnitsError):
        return f"more than {service.max_units_per_page} lines and marks on the page"
    if isinstance(error, OutcomeUnknownError):
        return UNKNOWN_OUTCOME
    status = getattr(error, "status_code", None)
    return f"{type(error).__name__}, HTTP {status}" if status else type(error).__name__


async def read_pages(
    source: Path,
    plan: Plan,
    output: Path,
    settings: Settings,
    service: ServiceSettings,
    options: BatchSettings,
    grants: RecognitionAuthorization,
    client_factory: ClientFactory = open_clients,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    stop: StopFlag | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Report:
    """Read every missing page of the plan, one finished run per page.

    A page that fails is reported and skipped. The run ends early when every page would fail the
    same way: refused access, other inputs, a disk error, or service failures page after page.
    """
    stop = stop or StopFlag()
    if settings.prompt_version != PROMPT_VERSION:
        raise ValueError("configured prompt version differs from the vision adapter prompt")
    reader = open_pdf(source, settings)
    source_sha256 = file_hash(source)
    # The whole range, before any client exists or any call is billed.
    authorize(grants, service, source_sha256, plan.pages)
    write_json(output / INPUTS_FILE, check_inputs(output, source_sha256, service, settings))
    work = output / "recognition"
    pacer = Pacer(service.vision_requests_per_minute, sleep)
    outcomes = [PageOutcome(page=number, status="read before") for number in plan.done]
    missing = plan.missing
    started = clock()

    async def pace() -> None:
        stop.check()  # before the request is recorded as sent
        await pacer()

    async def read_one(number: int, clients: tuple[Any, Any]) -> None:
        result = await recognize_page(
            source,
            reader,
            number,
            source_sha256,
            settings,
            service,
            grants,
            clients,
            work,
            pace,
            sleep,
        )
        folder = run_folder(output, number)
        evidence_path = folder / "evidence.json"
        # Written once: another digest would make it another run of the same page.
        if not evidence_path.exists():
            write_json(
                evidence_path,
                build_evidence(source_sha256, {number: result}, settings, service, grants),
            )
        analyze(source, evidence_path, folder, str(number), settings)

    def failed(number: int, error: Exception) -> None:
        reason = page_reason(error, service)
        outcomes.append(PageOutcome(page=number, status="failed", reason=reason))
        LOGGER.warning("Page %d failed: %s", number, reason)

    async def read_all() -> str:
        """Why the run ended before the last page; empty when it did not."""
        failures_in_a_row = 0
        async with client_factory(service, settings) as clients:
            for position, number in enumerate(missing, start=1):
                try:
                    stop.check()
                    await read_one(number, clients)
                except StopRequestedError:
                    return "stopped by the operator"
                except OtherRequestError:
                    return "the folder holds results of other recognition inputs"
                except OSError as error:
                    return f"a local file could not be read or written ({type(error).__name__})"
                except (AzureError, OpenAIError) as error:
                    failed(number, error)
                    status = getattr(error, "status_code", None)
                    if status in STOPPING_STATUS or isinstance(error, ClientAuthenticationError):
                        return "the service refused access; check sign-in, VPN and roles"
                    # Refused content counts too: a request the service never accepts would
                    # otherwise fail every page, each after its page read is billed.
                    failures_in_a_row += 1
                    if failures_in_a_row >= options.max_service_failures:
                        return f"the service failed on {failures_in_a_row} pages in a row"
                except (ValueError, KeyError, TypeError, PdfReadError, PdfiumError) as error:
                    failed(number, error)
                else:
                    failures_in_a_row = 0
                    outcomes.append(PageOutcome(page=number, status="read"))
                    left = len(missing) - position
                    LOGGER.info(
                        "Page %d is read (%d of %d)%s",
                        number,
                        position,
                        len(missing),
                        f"; about {duration((clock() - started) / position * left)} left"
                        if left
                        else "",
                    )
        return ""

    stopped = "interrupted" if missing else ""  # unless the loop ends by itself
    try:
        if missing:
            stopped = await read_all()
    finally:
        usage = Usage()
        for number in plan.pages:
            usage = usage.plus(spent(work, number, settings.max_json_bytes))
        price = list_price(usage, service)
        failures = sum(outcome.status == "failed" for outcome in outcomes)
        report = Report(
            vision_model=service.vision_model,
            recognition_profile=service.recognition_profile,
            requested=len(plan.pages),
            read=len(outcomes) - failures,
            failed=failures,
            not_reached=len(plan.pages) - len(outcomes),
            stopped=stopped,
            seconds=round(clock() - started, 1),
            usage=usage,
            list_price_usd=None if price is None else round(price, 4),
            pages=sorted(outcomes, key=lambda outcome: outcome.page),
        )
        write_json(output / REPORT_FILE, report)
    return report


def log_report(report: Report) -> None:
    LOGGER.info(
        "Result: %d of %d pages read, %d failed, %d not reached; this run took %s",
        report.read,
        report.requested,
        report.failed,
        report.not_reached,
        duration(report.seconds),
    )
    LOGGER.info(
        "These pages used so far: %d Document Intelligence pages, %d vision requests, %d tokens "
        "in, %d tokens out; %s at list prices",
        report.usage.layout_pages,
        report.usage.units,
        report.usage.prompt_tokens,
        report.usage.completion_tokens,
        money(report.list_price_usd),
    )
    for outcome in report.pages:
        if outcome.status == "failed":
            LOGGER.warning("Page %d is not read: %s", outcome.page, outcome.reason)
    if report.stopped:
        LOGGER.error(
            "The run ended early: %s. Run the command again to read the pages left", report.stopped
        )


def main(
    argv: list[str] | None = None,
    client_factory: ClientFactory = open_clients,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--pages", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authorization", type=Path)
    parser.add_argument(
        "--start", action="store_true", help="send the pages; without it, plan only"
    )
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    if args.start and not args.authorization:
        parser.error("--start needs --authorization")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in SDK_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        service = load_service_settings()
    except ValidationError:
        # Pydantic messages echo the input value, which may be an endpoint or tenant.
        LOGGER.error("Live recognition settings are invalid; check the environment values")
        return 1
    except ValueError as error:
        # The message lists only the missing variable names, never their values.
        LOGGER.error("%s", error)
        return 1
    options = BatchSettings()
    stop = StopFlag()

    def ask_to_stop(_signal: int, _frame: object) -> None:
        if stop.requested:
            raise KeyboardInterrupt
        stop.requested = True
        LOGGER.warning(
            "Stopping once the current request is answered. Ctrl+C again stops at once, and can "
            "leave that request without a known outcome"
        )

    try:
        settings = load_settings(args.config)
        grants = (
            RecognitionAuthorization.model_validate(
                read_json(args.authorization, settings.max_json_bytes)
            )
            if args.authorization
            else None
        )
        plan = make_plan(args.source, args.pages, args.output, settings, service, grants)
        log_plan(plan, service, options, grants is not None)
        if not args.start or grants is None:
            LOGGER.info("Nothing was sent. Add --start to read the pages")
            return 0
        if plan.not_approved:
            raise BatchError("the approval does not cover every page; nothing was sent")
        previous = signal.signal(signal.SIGINT, ask_to_stop)
        try:
            report = asyncio.run(
                read_pages(
                    args.source,
                    plan,
                    args.output,
                    settings,
                    service,
                    options,
                    grants,
                    client_factory,
                    sleep,
                    stop,
                )
            )
        finally:
            signal.signal(signal.SIGINT, previous)
        log_report(report)
        return 1 if report.failed or report.not_reached else 0
    except KeyboardInterrupt:
        LOGGER.error("Stopped at once; a request may be left without a known outcome")
        return 1
    except BatchError as error:
        LOGGER.error("%s", error)
        return 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        PdfReadError,
        json.JSONDecodeError,
        AzureError,
        OpenAIError,
    ) as error:
        # Never log service messages, endpoints, document text, file names or identifiers.
        LOGGER.error(
            "Batch reading failed (%s); inspect inputs, approval and sign-in", type(error).__name__
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
