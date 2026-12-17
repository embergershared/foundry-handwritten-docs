"""Opt-in live recognition: the only module that builds network clients.

Renders approved pages, runs Document Intelligence layout and the vision model on them, and
writes schema-version-1 `evidence.json` for the offline `analyze` stage. Every page's
`local_review` is written unattested: only a person who inspected the page can attest it.
"""

import argparse
import asyncio
import hashlib
import io
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

from azure.ai.documentintelligence.aio import DocumentIntelligenceClient
from azure.core.exceptions import AzureError, ClientAuthenticationError
from azure.core.pipeline.transport import AsyncioRequestsTransport
from azure.identity.aio import AzureCliCredential, get_bearer_token_provider
from openai import (
    APIStatusError,
    AsyncAzureOpenAI,
    AsyncOpenAI,
    ContentFilterFinishReasonError,
    LengthFinishReasonError,
    OpenAIError,
)
from PIL import Image
from pydantic import ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .config import ServiceSettings, Settings, load_service_settings, load_settings
from .extraction import parse_di
from .layout import PROFILE_VERSION, find_table_of_contents, hint, place
from .models import Proposal, VisionResult
from .pdf import geometry, open_pdf, render
from .pipeline import protect_output
from .services import (
    PROMPT,
    PROMPT_VERSION,
    DocumentIntelligence,
    FoundryVision,
    OutcomeUnknownError,
    RecognitionAuthorization,
    UnitReading,
)
from .storage import digest, file_hash, read_json, select_pages, write_json
from .units import Unit, band_image, line_units, spot_units

LOGGER = logging.getLogger(__name__)
DI_MODEL = "prebuilt-layout"
COGNITIVE_SERVICES_SCOPE = "https://cognitiveservices.azure.com/.default"
UNATTESTED = {"reviewer": "", "protection_complete": False, "ocr_complete": False, "protected": []}
# Their INFO records include request URLs, i.e. the service endpoints.
SDK_LOGGERS = ("azure", "httpx", "httpcore", "openai")
# The service answered, or no sign-in token was obtained and nothing was sent: the outcome is
# known, so a later deliberate rerun may submit again.
KNOWN_OUTCOME = (
    APIStatusError,
    ClientAuthenticationError,
    LengthFinishReasonError,
    ContentFilterFinishReasonError,
    ValueError,
)


class TooManyUnitsError(ValueError):
    """A page with more units than `max_units_per_page`; no vision request was sent."""


class OtherRequestError(ValueError):
    """The folder holds results of other recognition inputs; nothing may be added to it."""


Clients = tuple[Any, Any]
ClientFactory = Callable[[ServiceSettings, Settings], AbstractAsyncContextManager[Clients]]


@asynccontextmanager
async def open_clients(service: ServiceSettings, settings: Settings) -> AsyncIterator[Clients]:
    """Entra-only clients with no automatic resubmission; closed when the run ends."""
    credential = AzureCliCredential(tenant_id=service.tenant_id)
    try:
        di_client = DocumentIntelligenceClient(
            service.di_endpoint,
            credential,
            api_version=settings.di_api_version,
            # azure-core's requests-based async transport: no aiohttp dependency.
            transport=AsyncioRequestsTransport(),
            retry_total=0,
        )
        token_provider = get_bearer_token_provider(credential, COGNITIVE_SERVICES_SCOPE)
        # Reasoning models are called through the versionless v1 API, which carries
        # `reasoning_effort`; the default model keeps its dated API version.
        openai_client = (
            AsyncOpenAI(
                base_url=service.openai_endpoint.rstrip("/") + "/openai/v1/",
                api_key=token_provider,
                max_retries=0,
            )
            if service.openai_api_version == "v1"
            else AsyncAzureOpenAI(
                azure_endpoint=service.openai_endpoint,
                azure_ad_token_provider=token_provider,
                api_version=service.openai_api_version,
                max_retries=0,
            )
        )
        async with di_client, openai_client:
            yield di_client, openai_client
    finally:
        await credential.close()


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class Pacer:
    """Spreads requests evenly: Azure checks requests per minute over 1 or 10 second windows."""

    def __init__(
        self,
        per_minute: int,
        sleep: Callable[[float], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval, self.sleep, self.clock = 60 / per_minute, sleep, clock
        self.next: float | None = None

    async def __call__(self) -> None:
        now = self.clock()
        if self.next is not None and now < self.next:
            await self.sleep(self.next - now)
            now = self.next
        self.next = now + self.interval


def ink_settings(settings: Settings) -> dict[str, Any]:
    """The analysis settings that decide which missed-ink spots become units."""
    return {k: v for k, v in settings.model_dump().items() if k.startswith("ink")}


async def read_unit(
    adapter: FoundryVision,
    unit: Unit,
    band: bytes,
    key: str,
    folder: Path,
    pace: Callable[[], Awaitable[None]],
    context: str | None = None,
) -> dict[str, Any]:
    """One unit: reuse its saved answer, else one paced request, saved before returning."""
    path = folder / f"{unit.id}.json"
    if path.exists():
        saved = read_json(path, 1_000_000)
        if saved.get("key") != key:
            raise OtherRequestError(
                "unit result belongs to another request; use a new output directory"
            )
        return saved | {"reused": True}
    marker = folder / f"{unit.id}-submission.json"
    if marker.exists():
        raise OutcomeUnknownError(
            "vision outcome unknown for a unit; check service usage, then delete its "
            "submission marker deliberately before retrying"
        )
    await pace()
    write_json(marker, {"key": key, "status": "submitting"})
    try:
        reading = await adapter.read(unit.id, band, context)
    except KNOWN_OUTCOME:
        # An error status (a 429 after its retries included), truncation, a content filter,
        # a refusal or an invalid answer: the outcome is known.
        marker.unlink()
        raise
    # Any other failure (connection loss, timeout, cancellation) keeps the marker.
    saved = {"key": key, "reading": reading.model_dump(mode="json")}
    write_json(path, saved)
    marker.unlink()
    return saved | {"reused": False}


def authorize(
    grants: RecognitionAuthorization,
    service: ServiceSettings,
    source_sha256: str,
    pages: list[int],
) -> None:
    """Check every grant for every page before any client exists or any call is billed."""
    for number in pages:
        grants.document_intelligence.check(service.di_endpoint, source_sha256, number)
        grants.vision.check(service.openai_endpoint, source_sha256, number)


def request_inputs(service: ServiceSettings, settings: Settings) -> list[Any]:
    """Everything besides the page itself that changes what is sent or how it is cut."""
    return [
        settings.di_api_version,
        DI_MODEL,
        service.render_dpi,
        sorted(service.di_features),
        digest(PROMPT),
        PROMPT_VERSION,
        service.vision_deployment,
        service.openai_api_version,
        service.vision_model,
        service.vision_reasoning_effort,
        service.max_units_per_page,
        service.band_margin_points,
        service.target_padding_points,
        service.target_line_points,
        service.vision_max_output_tokens,
        ink_settings(settings),
        service.page_profiles and PROFILE_VERSION,
    ]


async def recognize_page(
    source: Path,
    reader: PdfReader,
    number: int,
    source_sha256: str,
    settings: Settings,
    service: ServiceSettings,
    grants: RecognitionAuthorization,
    clients: Clients,
    work: Path,
    pace: Callable[[], Awaitable[None]],
    sleep: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    """One page: reuse a completed result, else DI layout, then a vision reading of every unit.

    The page is saved as complete only once every unit has an answer (EMPTY counts).
    """
    geom = geometry(reader, number)
    # The recognition image may be finer than the analysis raster; DI and vision coordinates
    # are scaled by page size, so the analysis stage is unaffected.
    image = render(source, geom, settings.model_copy(update={"dpi": service.render_dpi}))
    try:
        page_png = png_bytes(image)
        key = digest(
            [
                source_sha256,
                number,
                hashlib.sha256(page_png).hexdigest(),
                *request_inputs(service, settings),
            ]
        )
        result_path = work / f"page-{number}.json"
        if result_path.exists():
            saved = read_json(result_path, settings.max_json_bytes)
            if saved.get("key") != key:
                raise OtherRequestError(
                    "recognition result belongs to another request; use a new output directory"
                )
            LOGGER.info("Page %d reused from a completed recognition; no service call", number)
            return saved | {"reused": True}
        di_client, openai_client = clients
        started = time.monotonic()
        # DI's result is saved on its own, so a rerun after a failed unit goes straight back to
        # the units still missing.
        di_path = work / f"page-{number}-di.json"
        if di_path.exists():
            saved_di = read_json(di_path, settings.max_json_bytes)
            if saved_di.get("key") != key:
                raise OtherRequestError(
                    "recognition result belongs to another request; use a new output directory"
                )
            raw = saved_di["di"]
        else:
            # One page per request, deliberately (grouped-requests exception): the grouped form,
            # batch analysis, reads documents from Blob Storage, which this project does not
            # have, and a page's result must resume and fail on its own
            # (https://learn.microsoft.com/azure/ai-services/document-intelligence/prebuilt/batch-analysis).
            raw = await DocumentIntelligence(
                di_client,
                grants.document_intelligence,
                service.di_endpoint,
                source_sha256,
                number,
                service.di_features,
            ).recognize(page_png, work / f"page-{number}-di-operation.json")
            write_json(di_path, {"key": key, "di": raw})
        words = parse_di(raw, geom)
        units = line_units(raw, words) + spot_units(image, geom, words, settings)
        if len(units) > service.max_units_per_page:
            raise TooManyUnitsError(
                "units exceed max_units_per_page; raise the limit to read this page"
            )
        toc = find_table_of_contents(raw, geom) if service.page_profiles else None
        contexts = {
            unit.id: hint(place(toc, words, unit.word_indexes, unit.box)) if toc else None
            for unit in units
        }
        if toc:
            LOGGER.info(
                "Page %d is a table of contents; %d of %d units get a column context",
                number,
                sum(1 for c in contexts.values() if c),
                len(units),
            )
        adapter = FoundryVision(
            openai_client,
            grants.vision,
            service.openai_endpoint,
            source_sha256,
            number,
            service.vision_deployment,
            service.vision_max_output_tokens,
            service.vision_rate_limit_retries,
            service.vision_rate_limit_max_wait_seconds,
            sleep,
            service.vision_reasoning_effort,
        )
        folder = work / f"page-{number}-units"
        answers = []
        # One request per unit, deliberately (grouped-requests exception): the single request
        # carrying every crop answered for a sample and skipped most of a dense page (#25), and
        # a unit's answer must be tied to it by ID. Chat completions take one conversation per
        # request; the grouped form, the Batch API, needs a Global Batch deployment and answers
        # within 24 hours (https://learn.microsoft.com/azure/ai-foundry/openai/how-to/batch).
        for unit in units:
            band = band_image(
                image,
                geom,
                unit,
                service.band_margin_points,
                service.target_padding_points,
                service.target_line_points,
            )
            band_png = png_bytes(band)
            band.close()
            context = contexts[unit.id]
            unit_key = digest(
                [
                    key,
                    unit.id,
                    unit.box,
                    unit.word_indexes,
                    hashlib.sha256(band_png).hexdigest(),
                    context,
                ]
            )
            answers.append(
                (unit, await read_unit(adapter, unit, band_png, unit_key, folder, pace, context))
            )
        readings = [(unit, UnitReading.model_validate(a["reading"])) for unit, a in answers]
        vision = VisionResult(
            status="complete",
            proposals=[
                Proposal(
                    id=unit.id,
                    box=unit.box,
                    text=reading.text,
                    kind=reading.kind,
                    uncertainty=reading.uncertainty,
                    alternatives=reading.alternatives,
                    word_indexes=unit.word_indexes,
                    empty=reading.empty,
                )
                for unit, reading in readings
            ],
            protected=[],
            model=",".join(sorted({reading.model for _, reading in readings})) or "none",
            prompt_version=PROMPT_VERSION,
            usage={
                "prompt_tokens": sum(r.usage.get("prompt_tokens", 0) for _, r in readings),
                "completion_tokens": sum(r.usage.get("completion_tokens", 0) for _, r in readings),
                "units": len(units),
                "reused_units": sum(1 for _, a in answers if a["reused"]),
                "context_units": sum(1 for c in contexts.values() if c),
            },
        )
        result = {
            "key": key,
            "seconds": round(time.monotonic() - started, 3),
            "di": raw,
            "vision": vision.model_dump(mode="json"),
        }
        write_json(result_path, result)
        LOGGER.info(
            "Page %d recognized in %.1f s (%d units)", number, result["seconds"], len(units)
        )
        return result | {"reused": False}
    finally:
        image.close()


async def recognize_pages(
    source: Path,
    pages: str,
    output: Path,
    settings: Settings,
    service: ServiceSettings,
    grants: RecognitionAuthorization,
    client_factory: ClientFactory = open_clients,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """Authorize everything first, then recognize pages one at a time and write evidence."""
    protect_output(source, output)
    if settings.prompt_version != PROMPT_VERSION:
        raise ValueError("configured prompt version differs from the vision adapter prompt")
    reader = open_pdf(source, settings)
    selected = select_pages(pages, len(reader.pages), settings.max_pages)
    source_sha256 = file_hash(source)
    authorize(grants, service, source_sha256, selected)
    work = output / "recognition"
    results: dict[int, dict[str, Any]] = {}
    pace = Pacer(service.vision_requests_per_minute, sleep)
    async with client_factory(service, settings) as clients:
        for number in selected:
            results[number] = await recognize_page(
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
    evidence = build_evidence(source_sha256, results, settings, service, grants)
    write_json(output / "evidence.json", evidence)
    return evidence


def build_evidence(
    source_sha256: str,
    results: dict[int, dict[str, Any]],
    settings: Settings,
    service: ServiceSettings,
    grants: RecognitionAuthorization,
) -> dict[str, Any]:
    """The schema-version-1 evidence of completed pages, unattested."""
    selected = sorted(results)
    usages = [results[n]["vision"]["usage"] for n in selected]
    return {
        "schema_version": "1",
        "source_sha256": source_sha256,
        "provenance": {
            "mode": "live",
            "target_reference": {
                "document_intelligence": grants.document_intelligence.target_reference,
                "vision": grants.vision.target_reference,
            },
            "data_permission_reference": {
                "document_intelligence": grants.document_intelligence.data_permission_reference,
                "vision": grants.vision.data_permission_reference,
            },
            "recognition": {
                "profile": service.recognition_profile,
                "render_dpi": service.render_dpi,
                "di_features": sorted(service.di_features),
                "page_profiles": service.page_profiles,
                "profile_version": PROFILE_VERSION if service.page_profiles else None,
            },
            "document_intelligence": {"api_version": settings.di_api_version, "model": DI_MODEL},
            "vision": {
                "model_profile": service.vision_model,
                "deployment": service.vision_deployment,
                "api_version": service.openai_api_version,
                "reasoning_effort": service.vision_reasoning_effort,
                "prompt_version": PROMPT_VERSION,
                "models": sorted({results[n]["vision"]["model"] for n in selected}),
            },
            "units": {
                "max_per_page": service.max_units_per_page,
                "band_margin_points": service.band_margin_points,
                "target_padding_points": service.target_padding_points,
                "requests_per_minute": service.vision_requests_per_minute,
                "max_output_tokens": service.vision_max_output_tokens,
            },
            "usage": {
                "pages": len(selected),
                "reused_pages": sum(1 for n in selected if results[n]["reused"]),
                "prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usages),
                "completion_tokens": sum(u.get("completion_tokens", 0) for u in usages),
                "seconds": {str(n): results[n]["seconds"] for n in selected},
            },
            "limitations": "Unreviewed service output; local inspection is not attested",
        },
        "pages": [
            {
                "source_page": n,
                "di": results[n]["di"],
                "vision": results[n]["vision"],
                "local_review": dict(UNATTESTED),
            }
            for n in selected
        ],
    }


def main(
    argv: list[str] | None = None,
    client_factory: ClientFactory = open_clients,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pages", required=True)
    parser.add_argument("--authorization", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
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
    try:
        settings = load_settings(args.config)
        grants = RecognitionAuthorization.model_validate(
            read_json(args.authorization, settings.max_json_bytes)
        )
        evidence = asyncio.run(
            recognize_pages(
                args.source,
                args.pages,
                args.output,
                settings,
                service,
                grants,
                client_factory,
                sleep,
            )
        )
        LOGGER.info("Recognition wrote evidence for %d page(s)", len(evidence["pages"]))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ValidationError,
        PdfReadError,
        json.JSONDecodeError,
        AzureError,
        OpenAIError,
    ) as error:
        # Never log service messages, endpoints, document text, file names or identifiers.
        status = getattr(error, "status_code", None)
        LOGGER.error(
            "Recognition failed (%s%s); inspect inputs, approval, sign-in and network access",
            type(error).__name__,
            f", HTTP {status}" if status else "",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
